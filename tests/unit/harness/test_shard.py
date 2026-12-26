"""One shard of a matrix, run by run, then its aggregate (ticket 3.2, AC4).

`eoa.harness.shard.run_shard` runs exactly the shard's runs through `run_one`, writes the shard's
aggregate with the checker beside the run directories, prints it, and ends with status 1 when a
run of a cell with an expectation shows something else. The stack is `FakeStack`.
"""

from __future__ import annotations

import csv
import errno
import io
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from harness_fakes import GIT_SHA, FakeStack

from eoa.checker.aggregate import COLUMNS, aggregate
from eoa.checker.files import InputError
from eoa.harness import HarnessError
from eoa.harness import shard as shard_module
from eoa.harness.matrix import Cell, Expectation, Matrix, Shard
from eoa.harness.run import Result
from eoa.harness.shard import run_shard
from eoa.services import contract
from eoa.services.contract import RunConfig

CLEAN = Cell.parse("sync/none/none")
T4 = Cell.parse("sync/none/T4")
VERSIONS: dict[str, Any] = {"launcher": "allinone", "git_sha": GIT_SHA}


def charges(count: int, **stated: Any) -> Expectation:
    """`count` duplicate charges and no duplicate email in every run of a cell."""
    return Expectation(duplicates={"payments.charge": count, "email.send": 0}, **stated)


def smoke(expect: dict[Cell, Expectation] | None = None, runs: int = 3) -> Matrix:
    return Matrix(
        name="smoke",
        runs=runs,
        shards=1,
        cells=(CLEAN, T4),
        expect={CLEAN: charges(0), T4: charges(1)} if expect is None else expect,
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
        "[1/6] p1-w1-sync-none-none-s000 run_complete duplicates=0 duplicated=- missing=0"
        " belief_mismatch=false restarts=0 run_ms=900"
    )
    assert lines[4] == (
        "[4/6] p1-w1-sync-none-T4-s000 run_complete duplicates=1 duplicated=payments.charge:1"
        " missing=0 belief_mismatch=true restarts=1 run_ms=900"
    )
    path = tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv"
    assert f"aggregate {path}:" in lines
    header = lines.index(",".join(COLUMNS))
    assert lines[header : header + 3] == path.read_text(encoding="utf-8").splitlines()
    # The last line is the summary: the runs made, those that failed, those off expectation.
    assert re.fullmatch(
        r"matrix smoke shard 1/1: 6 runs made in \d+\.\d s, 0 ended run_failed,"
        r" 0 off their cell's expectation: every expectation met",
        lines[-1],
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
    status, text = shard_of(tmp_path, stack, smoke({CLEAN: charges(0), T4: charges(0)}))
    assert status == 1
    lines = text.splitlines()
    unexpected = [line for line in lines if line.startswith("UNEXPECTED")]
    assert unexpected == [
        f"UNEXPECTED: {run_id} (sync/none/T4) shows duplicates payments.charge: 1,"
        " email.send: 0, restarts: 1, belief_mismatch: true, 0 missing and ended run_complete;"
        " its cell expects duplicates payments.charge: 0, email.send: 0, none missing and"
        " run_complete"
        for run_id in (
            "p1-w1-sync-none-T4-s000",
            "p1-w1-sync-none-T4-s001",
            "p1-w1-sync-none-T4-s002",
        )
    ]
    assert lines[-1].endswith(
        ", 0 ended run_failed, 3 off their cell's expectation: NOT AS EXPECTED"
    )
    # Every run was still made and aggregated.
    assert len(stack.ran) == 6
    assert (tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv").is_file()


def test_a_duplicate_of_another_tool_does_not_meet_the_expectation(tmp_path: Path) -> None:
    # One duplicate in every run, as `sync/none/T4` expects, but of the email: the count of
    # duplicates alone would let it pass for the duplicate charge.
    stack = FakeStack(duplicated="email")
    status, text = shard_of(tmp_path, stack, cell=T4)
    assert status == 1
    unexpected = [line for line in text.splitlines() if line.startswith("UNEXPECTED")]
    assert len(unexpected) == 3
    assert "shows duplicates payments.charge: 0, email.send: 1," in unexpected[0]
    assert "expects duplicates payments.charge: 1, email.send: 0," in unexpected[0]
    assert shard_of(tmp_path / "charge", FakeStack(), cell=T4)[0] == 0


def test_a_tool_the_expectation_does_not_name_must_show_no_duplicate(tmp_path: Path) -> None:
    only_charge = Expectation(duplicates={"payments.charge": 0})
    stack = FakeStack(duplicated="email")
    status, text = shard_of(tmp_path, stack, smoke({T4: only_charge}), cell=T4)
    assert status == 1
    assert text.count("UNEXPECTED") == 3


@pytest.mark.parametrize(
    ("stated", "status"),
    [
        ({}, 0),
        ({"belief_mismatch": True}, 0),
        ({"belief_mismatch": False}, 1),
        ({"restarts": 1}, 0),
        ({"restarts": 0}, 1),
        ({"restarts": 1, "belief_mismatch": True}, 0),
    ],
)
def test_the_belief_and_the_restarts_are_compared_where_the_expectation_states_them(
    tmp_path: Path, stack: FakeStack, stated: dict[str, Any], status: int
) -> None:
    # A run that crashes at T4 restarts once and ends with a belief mismatch.
    found, text = shard_of(tmp_path, stack, smoke({T4: charges(1, **stated)}), cell=T4)
    assert found == status
    assert text.count("UNEXPECTED") == (3 if status else 0)


def test_a_failed_run_is_off_its_cells_expectation(tmp_path: Path) -> None:
    status, text = shard_of(tmp_path, FakeStack(status="run_failed"), smoke({CLEAN: charges(0)}))
    assert status == 1
    assert text.count("UNEXPECTED") == 3
    assert "ended run_failed" in text


def test_a_cell_without_an_expectation_is_only_recorded(tmp_path: Path, stack: FakeStack) -> None:
    status, text = shard_of(tmp_path, stack, smoke({}))
    assert status == 0
    assert "UNEXPECTED" not in text
    assert text.splitlines()[-1].endswith(
        ", 0 ended run_failed, 0 off their cell's expectation: no expectation to meet"
    )


# --- A failed run fails its shard, in every matrix ----------------------------------------------


def test_a_failed_run_ends_the_shard_with_status_1_without_any_expectation(
    tmp_path: Path,
) -> None:
    # No fault of a cell makes a run end with `run_failed` (plan Section 4.3): it is a worker
    # past its timeout, the restart limit or a stopped agent host. A matrix without
    # expectations, as baseline is, must not pass with such runs.
    stack = FakeStack(status="run_failed")
    status, text = shard_of(tmp_path, stack, smoke({}), shard="1/3")
    assert status == 1
    lines = text.splitlines()
    assert [line for line in lines if line.startswith("FAILED")] == [
        "FAILED: p1-w1-sync-none-none-s000 (sync/none/none) ended run_failed",
        "FAILED: p1-w1-sync-none-T4-s000 (sync/none/T4) ended run_failed",
    ]
    assert "UNEXPECTED" not in text
    assert re.fullmatch(
        r"matrix smoke shard 1/3: 2 runs made in \d+\.\d s, 2 ended run_failed"
        r" \(p1-w1-sync-none-none-s000, p1-w1-sync-none-T4-s000\),"
        r" 0 off their cell's expectation: NOT AS EXPECTED",
        lines[-1],
    )


def test_a_failed_run_stays_judged_and_counted_in_the_aggregate(tmp_path: Path) -> None:
    # ADR 0008: a failed run is never dropped. Every run of the shard was made, each has its
    # verdict, and the aggregate counts them in `failed_runs`.
    stack = FakeStack(status="run_failed")
    status, _ = shard_of(tmp_path, stack, smoke({}))
    assert status == 1
    assert len(stack.ran) == 6
    for run_id in run_dirs(tmp_path):
        assert (contract.run_dir(tmp_path, run_id) / "verdict.json").is_file()
    found = rows(tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv")
    assert [(row["runs"], row["failed_runs"]) for row in found] == [("3", "3"), ("3", "3")]


# --- The host's layout: one directory per execution (ADR 0005, Section 5) -----------------------


def test_the_checker_aggregates_one_executions_directory_on_the_host(tmp_path: Path) -> None:
    # `make matrix` copies each shard's run directories and its aggregate to
    # experiments/runs/<prefix>/, and a run directory without a verdict to <prefix>.incomplete/.
    # The matrix's cells.csv is the checker's aggregate over <prefix>/: all shards, no other
    # execution, no half-written run.
    host = tmp_path / "host" / contract.RUNS_ROOT
    for index in (1, 2):
        root = tmp_path / f"shard-{index}"
        assert shard_of(root, FakeStack(), shard=f"{index}/2")[0] == 0
        shutil.copytree(root / contract.RUNS_ROOT, host / "p1", dirs_exist_ok=True)
    assert sorted(path.name for path in (host / "p1").iterdir() if path.is_file()) == [
        "p1-cells-1of2.csv",
        "p1-cells-2of2.csv",
    ]
    whole = aggregate(host / "p1")
    assert [(row["fault"], row["runs"], row["duplicate_runs"]) for row in whole] == [
        ("none", "3", "0"),
        ("T4", "3", "3"),
    ]
    # Beside it, a half-written run and another execution: neither reaches the aggregate.
    (host / "p1.incomplete" / "p1-w1-sync-none-T4-s009").mkdir(parents=True)
    shutil.copytree(tmp_path / "shard-1" / contract.RUNS_ROOT, host / "p2")
    assert aggregate(host / "p1") == whole
    # And the directory that holds every execution is no execution: the checker refuses it.
    with pytest.raises(ValueError, match=r"no verdict\.json"):
        aggregate(host)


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


def test_an_aggregate_that_cannot_be_written_stops_the_shard_naming_it(
    tmp_path: Path, stack: FakeStack, disk_full: Callable[[str], None]
) -> None:
    # A full disk is no defect of the harness: the shard could not be run (#97).
    disk_full("-cells-1of1.csv")
    with pytest.raises(HarnessError) as caught:
        shard_of(tmp_path, stack)
    assert str(tmp_path / contract.RUNS_ROOT / "p1-cells-1of1.csv") in str(caught.value)
    assert "cannot be written" in str(caught.value)
    assert "cannot be read" not in str(caught.value)


# --- Read or written: the shard names the failure that happened (#117, AC3) ---------------------

# The system's refusal with the path it names, as at `open`, and without one, as at a `read` or
# a `write` of a file that is open: the reason must not depend on the error naming a path.
REFUSALS = [
    lambda path: PermissionError(errno.EACCES, "Permission denied", str(path)),
    lambda path: OSError(errno.EIO, "Input/output error"),
]
REFUSAL_IDS = ["with-its-path", "without-a-path"]


@pytest.mark.parametrize("refusal", REFUSALS, ids=REFUSAL_IDS)
def test_a_run_directory_that_cannot_be_read_stops_the_shard_saying_read(
    tmp_path: Path,
    stack: FakeStack,
    monkeypatch: pytest.MonkeyPatch,
    refusal: Callable[[Path], OSError],
) -> None:
    # The shard's runs are made; the checker then reads each run directory to aggregate them,
    # and only it reads a `verdict.json`. Nothing was written, so nothing "cannot be written".
    read_bytes = Path.read_bytes

    def read_or_fail(self: Path) -> bytes:
        if self.name == "verdict.json":
            raise refusal(self)
        return read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_or_fail)
    with pytest.raises(HarnessError) as caught:
        shard_of(tmp_path, stack)
    message = str(caught.value)
    assert "cannot be read" in message
    assert "cannot be written" not in message
    assert str(tmp_path / contract.RUNS_ROOT) in message
    assert refusal(tmp_path).strerror in message
    assert len(stack.ran) == 6
    assert not list((tmp_path / contract.RUNS_ROOT).glob("*.csv"))


@pytest.mark.parametrize("refusal", REFUSALS, ids=REFUSAL_IDS)
def test_an_aggregate_that_cannot_be_written_is_not_one_that_cannot_be_read(
    tmp_path: Path,
    stack: FakeStack,
    monkeypatch: pytest.MonkeyPatch,
    refusal: Callable[[Path], OSError],
) -> None:
    opened = Path.open

    def open_or_fail(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if "w" in mode and self.name == "p1-cells-1of1.csv":
            raise refusal(self)
        return opened(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_or_fail)
    with pytest.raises(HarnessError) as caught:
        shard_of(tmp_path, stack)
    message = str(caught.value)
    assert f"{tmp_path / contract.RUNS_ROOT / 'p1-cells-1of1.csv'} cannot be written" in message
    assert "cannot be read" not in message
    assert refusal(tmp_path).strerror in message


def test_an_aggregate_that_cannot_be_read_back_stops_the_shard_saying_read(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The shard prints the aggregate from the file the checker wrote.
    opened = Path.open

    def open_or_fail(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if "w" not in mode and self.name == "p1-cells-1of1.csv":
            raise OSError(errno.EIO, "Input/output error", str(self))
        return opened(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_or_fail)
    with pytest.raises(HarnessError) as caught:
        shard_of(tmp_path, stack)
    message = str(caught.value)
    assert f"{tmp_path / contract.RUNS_ROOT / 'p1-cells-1of1.csv'} cannot be read" in message
    assert "cannot be written" not in message


def test_a_runs_directory_that_cannot_be_made_stops_the_shard_before_any_run(
    tmp_path: Path, stack: FakeStack
) -> None:
    # The runs directory is a regular file: no user, root included, makes a directory under it.
    (tmp_path / contract.RUNS_ROOT).parent.mkdir(parents=True)
    (tmp_path / contract.RUNS_ROOT).write_text("", encoding="utf-8")
    with pytest.raises(HarnessError, match="cannot be created") as caught:
        shard_of(tmp_path, stack)
    assert str(tmp_path / contract.RUNS_ROOT) in str(caught.value)
    assert stack.calls == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists a directory without permission")
def test_a_runs_directory_that_cannot_be_listed_stops_the_shard_before_any_run(
    tmp_path: Path, stack: FakeStack
) -> None:
    runs = tmp_path / contract.RUNS_ROOT
    runs.mkdir(parents=True)
    runs.chmod(0o000)
    try:
        with pytest.raises(HarnessError, match="cannot be read") as caught:
            shard_of(tmp_path, stack)
    finally:
        runs.chmod(0o755)
    assert str(runs) in str(caught.value)
    assert stack.calls == []


# --- An empty verdict.json, which a full disk leaves, is no verdict (#117, AC4) -----------------


def test_a_shard_a_full_disk_stops_at_a_verdict_leaves_that_run_without_one(
    tmp_path: Path, stack: FakeStack, disk_fills_at_the_verdict: Callable[[], None]
) -> None:
    # The disk fills while the first run's verdict is written: the shard stops there, with no
    # aggregate, and the run directory it leaves holds no `verdict.json`, not an empty one. So
    # the host's copy, which takes a run directory without that file for an incomplete run
    # (`<prefix>.incomplete/`, ADR 0005, Section 5), counts it as one.
    disk_fills_at_the_verdict()
    with pytest.raises(HarnessError, match="No space left on device"):
        shard_of(tmp_path, stack)
    assert run_dirs(tmp_path) == ["p1-w1-sync-none-none-s000"]
    left = contract.run_dir(tmp_path, "p1-w1-sync-none-none-s000")
    assert sorted(path.name for path in left.iterdir()) == sorted(
        set(contract.RUN_DIR_FILES) - {"verdict.json"}
    )
    assert not list((tmp_path / contract.RUNS_ROOT).glob("*.csv"))


def test_the_shards_aggregation_refuses_an_empty_verdict_and_counts_no_run(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    # However an empty `verdict.json` came to be among the shard's runs (a harness killed
    # between the open and the write), the aggregation never reads it as a run with a verdict:
    # the checker refuses the file by name, the shard stops (status 2 at the command line) and
    # no aggregate is written, so no cell's `runs` counts it.
    emptied = "p1-w1-sync-none-T4-s001"
    made = shard_module.run_one

    def run_then_empty(config: RunConfig, *args: Any) -> Result:
        result = made(config, *args)
        if config.run_id == emptied:
            (result.directory / "verdict.json").write_text("", encoding="utf-8")
        return result

    monkeypatch.setattr(shard_module, "run_one", run_then_empty)
    with pytest.raises(HarnessError) as caught:
        shard_of(tmp_path, stack)
    path = contract.run_dir(tmp_path, emptied) / "verdict.json"
    assert "the checker cannot aggregate" in str(caught.value)
    assert f"{path} is not JSON" in str(caught.value)
    assert len(stack.ran) == 6
    assert not list((tmp_path / contract.RUNS_ROOT).glob("*.csv"))
    # The checker's own command over the same directory: the same refusal, and no row.
    with pytest.raises(InputError, match=r"s001/verdict\.json is not JSON"):
        aggregate(tmp_path / contract.RUNS_ROOT)


@pytest.mark.parametrize("defect", [ValueError("a defect"), KeyError("a defect")])
def test_a_defect_of_the_checker_is_not_an_aggregate_the_checker_cannot_write(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch, defect: Exception
) -> None:
    # Only `InputError` is the checker's "this input is wrong"; any other `ValueError` of its
    # logic reaches the command line's last handler, status 70 (#97, AC3 and AC5).
    def write_cells(runs: Path, out: Path) -> None:
        raise defect

    monkeypatch.setattr(shard_module, "write_cells", write_cells)
    with pytest.raises(type(defect)) as caught:
        shard_of(tmp_path, stack)
    assert caught.value is defect


def test_runs_the_checker_refuses_are_an_aggregate_the_checker_cannot_write(
    tmp_path: Path, stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write_cells(runs: Path, out: Path) -> None:
        raise InputError(f"{runs} holds no run directory")

    monkeypatch.setattr(shard_module, "write_cells", write_cells)
    with pytest.raises(HarnessError, match=r"cannot aggregate .* holds no run directory"):
        shard_of(tmp_path, stack)


def test_more_shards_than_runs_stop_the_shard(tmp_path: Path, stack: FakeStack) -> None:
    with pytest.raises(ValueError, match="7 shards"):
        shard_of(tmp_path, stack, shard="1/7")
    assert stack.calls == []
